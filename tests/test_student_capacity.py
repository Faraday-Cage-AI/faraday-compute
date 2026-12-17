import asyncio
import json
import shutil
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_distill import prepare
from test_inference_study import URL
from test_inference_study import study as study
from test_serving_capacity import window
from test_workspace_mcp import operator, stdio, tool

from faraday_compute.api import create_app
from faraday_compute.efficiency.student_capacity import Report
from faraday_compute.efficiency.study import digest


def install(study, monkeypatch):
    folder, settings = study
    _, stamp = prepare(folder, settings.tenant)
    key = str(uuid4())
    root = folder.parent / key
    root.mkdir()
    shutil.copyfile(folder / "study.json", root / "study.json")
    student = root / "student-8.json"
    student.write_text('{"private":"canary"}')
    sha = digest(student)
    info = dict(
        id=key,
        study=stamp,
        model="test",
        state="completed",
        distill=True,
        source="local",
        students=[dict(bits=8, sha256=sha, count=2, correct=1)],
    )
    summary = root / "summary.json"
    summary.write_text(json.dumps(info))
    pin = dict(run_id=key, sha256=sha, bits=8, summary=digest(summary))
    w = window()
    w["receipt"] = digest(student)
    w["traffic"] = "test"
    w["models"] = {"quote": {**w["models"]["qwen3-8b"], "archive": sha}}
    data = dict(
        kind="local-linux-arm64-students-v1",
        tenant=settings.tenant,
        teachers={"test": {"quote": pin}},
        windows=[w],
    )
    path = folder.parent / "report.json"
    path.write_text(json.dumps(data))
    monkeypatch.setenv("FARADAY_STUDENT_CAPACITY_REPORT", str(path))
    monkeypatch.setenv("FARADAY_STUDENT_CAPACITY_SHA256", digest(path))
    return path, root, data


def test_report_uses_matched_traffic_and_tenant(study, monkeypatch):
    path, root, data = install(study, monkeypatch)
    folder, settings = study
    route = URL + "/capacity?classifiers=true"
    with TestClient(create_app(settings)) as http:
        assert http.get(route).status_code == 401
        http.headers["Authorization"] = "Bearer " + settings.token
        assert http.get(URL + "/capacity").json() == {"available": False}
        result = http.get(route).json()
        assert result["available"] and result["scope"] == data["kind"]
        assert "canary" not in json.dumps(result) and str(root) not in json.dumps(result)
        row = result["windows"][0]
        assert row["held_out"]["quote"] == {"bits": 8, "count": 2, "correct": 1}
        assert row["margin"] > 0.7 and not row["passes"]
        assert http.get(route + "&duty=0.1").json()["windows"][0]["margin"] < row["margin"]

    async def run():
        async with stdio(api, settings) as client:
            out = await tool(client, "compare_serving_capacity", classifiers=True)
            assert out["windows"] == result["windows"]

    with operator(settings) as api:
        asyncio.run(run())
    data["tenant"] = "other"
    path.write_text(json.dumps(data))
    monkeypatch.setenv("FARADAY_STUDENT_CAPACITY_SHA256", digest(path))
    with TestClient(create_app(settings)) as http:
        http.headers["Authorization"] = "Bearer " + settings.token
        assert http.get(route).json() == {"available": False}


@pytest.mark.parametrize("file", ["study.json", "summary.json", "student-8.json", "report.json"])
def test_revocation_and_replacement_checked_on_every_read(study, monkeypatch, file):
    report, root, _ = install(study, monkeypatch)
    _, settings = study
    with TestClient(create_app(settings)) as http:
        http.headers["Authorization"] = "Bearer " + settings.token
        route = URL + "/capacity?classifiers=true"
        assert http.get(route).status_code == 200
        target = report if file == report.name else root / file
        target.write_bytes(target.read_bytes() + b" ")
        assert http.get(route).status_code == 409
        target.unlink()
        assert http.get(route).status_code == 409


def test_rejects_unmatched_schedules_and_unknown_classifier(study, monkeypatch):
    _, _, data = install(study, monkeypatch)
    w = data["windows"][0]
    with pytest.raises(ValueError):
        Report.model_validate({**data, "windows": [w, w]})
    with pytest.raises(ValueError):
        Report.model_validate(
            {**data, "windows": [w, w | dict(receipt="f" * 64, schedule="b" * 64)]}
        )
    w["models"]["quote"]["archive"] = "b" * 64
    with pytest.raises(ValueError):
        Report.model_validate(data)


@pytest.mark.parametrize(
    "change", [{"target_rps": 512}, {"vcpu": 1}, {"wait_ms": 30}, {"implementation": "before"}]
)
def test_each_teacher_must_cover_the_same_load_profiles(study, monkeypatch, change):
    _, _, data = install(study, monkeypatch)
    data["teachers"]["other"] = data["teachers"]["test"]
    second = {**data["windows"][0], "traffic": "other", "receipt": "b" * 64}
    data["windows"].append(second)
    Report.model_validate(data)
    second.update(change)
    with pytest.raises(ValueError, match="Match target rates"):
        Report.model_validate(data)
