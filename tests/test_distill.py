import asyncio
import json
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference_study import URL, receipt
from test_inference_study import study as study
from test_numeric_calibration import install
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.api import create_app
from faraday_compute.efficiency import distill, runs
from faraday_compute.efficiency.study import calibration_data, digest, load_study


def prepare(folder, tenant, edit=None):
    install(folder)
    manifest = folder / "study.json"
    config = json.loads(manifest.read_bytes())
    transfer = folder / "transfer.jsonl"
    rows = [dict(id=f"transfer{i}", input=f"A {i} | B 12") for i in range(16)]
    if edit:
        rows[0].update(edit)
    transfer.write_text("".join(json.dumps(row) + "\n" for row in rows))
    config["transfer"] = {"sha256": digest(transfer)}
    runs.save(manifest, config)
    return load_study(folder, tenant)


@pytest.mark.parametrize(
    "bad",
    [
        {"input": 'new text\n{"B":1,"A":5}'},
        {"id": "fit0"},
        {"input": "A 0 | B 8"},
        {"expected": "ship"},
        {"input": "A 6 | B 1 | C ok"},
    ],
)
def test_disjoint_unlabeled_transfer(study, bad):
    folder, settings = study
    cfg, _ = prepare(folder, settings.tenant, bad)
    with pytest.raises(ValueError):
        distill.dataset(folder, cfg, calibration_data(folder, cfg))


def test_all_teacher_labels_required(study):
    folder, settings = study
    cfg, _ = prepare(folder, settings.tenant)
    prompts = distill.dataset(folder, cfg, calibration_data(folder, cfg))
    teacher = [dict(output="ship" if i % 2 else "hold", stop=True) for i in range(16)]
    for last in [dict(output="ship", stop=False), dict(output="unknown", stop=True)]:
        with pytest.raises(ValueError):
            distill.distill(cfg, prompts, [*teacher[:-1], last])
    with pytest.raises(ValueError):
        distill.distill(cfg, prompts, teacher[:-1])
    with pytest.raises(ValueError):
        distill.distill(cfg, prompts, [teacher[0]] * 16)


def test_student_run_and_stdio_predictions(study, monkeypatch):
    folder, settings = study
    cfg, stamp = prepare(folder, settings.tenant)

    def worker(folder, tenant, job, bits, fd):
        prompts = distill.dataset(folder, cfg, calibration_data(folder, cfg))
        raw = receipt()
        tuned = dict(raw, calibrated=True, fit_s=1, fit_examples=16)
        (job / "receipts.jsonl").write_text(json.dumps(raw) + "\n" + json.dumps(tuned) + "\n")
        teacher = [dict(output="ship" if i < 8 else "hold", stop=True) for i in range(16)]
        data = distill.save(
            job, bits, cfg, prompts, dict(seconds=3, answers=teacher), ["A 5 | B 1", "A 5 | B 22"]
        )
        runs.save(job / f"transfer-{bits}.json", data)

    monkeypatch.setattr(runs, "work", worker)
    key = str(uuid4())
    with TestClient(create_app(settings)) as api:
        api.headers["Authorization"] = "Bearer " + settings.token
        assert api.get(URL).json()["can_distill"]
        request = dict(
            id=key,
            study=stamp,
            model="test",
            repeats=1,
            approved=True,
            variants=[dict(bits=16, width=4, mode="prefix")],
            distill=True,
        )
        assert api.post(URL, json=request).status_code == 422
        assert api.post(URL, json={**request, "calibrate": True}).status_code == 202
        start = monotonic()
        while True:
            run = api.get(URL).json()["runs"][0]
            if run["state"] != "running":
                break
            assert monotonic() - start < 4
            sleep(0.01)
        assert run["state"] == "completed"
        (student,) = run["students"]
        assert student["count"] == 2 and student["correct"] == 1
        assert "decisions" not in student and student["teacher_usd"] == pytest.approx(0.003)
        assert "transfer0" not in json.dumps(run)
        trial = dict(
            run_id=key,
            sha256=student["sha256"],
            bits=16,
            evidence_kind="synthetic",
            rows=[dict(A=2, B=90), dict(A=10, B=90)],
        )
        post = URL + "/predict-student"
        assert api.post(post, json=trial).json()["predictions"] == ["ship", "hold"]
        for rows in [[], trial["rows"] * 17, [dict(A=True, B=2)]]:
            assert api.post(post, json={**trial, "rows": rows}).status_code == 422
        for change in [
            dict(rows=[dict(A=1)]),
            dict(bits=8),
            dict(run_id=str(uuid4())),
            dict(sha256="a" * 64),
            dict(rows=[dict(A=1, B=2, C=3)]),
        ]:
            assert api.post(post, json={**trial, **change}).status_code == 409

    async def exercise():
        async with stdio(remote, settings) as client:
            result = await tool(client, "inference_study", run_id=key)
            assert result["students"] == [student]
            assert result["learn_cutoffs"] is False
            name = "predict_distilled_batch"
            response = await tool(client, name, **trial)
            assert (
                response["predictions"] == ["ship", "hold"] and response["provider_requests"] == 0
            )
            file = folder / "runs" / key / "student-16.json"
            file.write_bytes(file.read_bytes() + b" ")
            await refused(client, name, **trial)

    with operator(settings) as remote:
        asyncio.run(exercise())


@pytest.mark.parametrize("variant", ["too-wide", "unknown", "valid"])
def test_category_checks_before_launch(study, variant):
    folder, settings = study
    prepare(folder, settings.tenant)
    config = json.loads((folder / "study.json").read_bytes())
    config["transfer"]["categories"] = ["State"]
    for name in ("prompts", "calibration", "transfer"):
        path = folder / f"{name}.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for i, row in enumerate(rows):
            tag = "new" if name == "prompts" and variant == "unknown" else "ready"
            if name == "transfer" and variant == "too-wide":
                tag = str(i)
            row["input"] += f" | State {tag}"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        if name == "prompts":
            config["prompts_sha256"] = digest(path)
        else:
            config["numeric" if name == "calibration" else name]["sha256"] = digest(path)
    runs.save(folder / "study.json", config)
    cfg, _ = load_study(folder, settings.tenant)
    training = calibration_data(folder, cfg)
    if variant == "valid":
        assert len(distill.dataset(folder, cfg, training)) == 16
    else:
        with pytest.raises(ValueError, match="encoded columns|cover all test categories"):
            distill.dataset(folder, cfg, training)
