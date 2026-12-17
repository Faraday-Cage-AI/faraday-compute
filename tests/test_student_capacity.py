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


def _pressure(**overrides):
    return (
        dict(
            training_vcpu=0.25,
            max_pending=256,
            max_in_flight=1,
            peak_pending=256,
            rejected=8,
            withdrawn=0,
        )
        | overrides
    )


def test_failures_are_separate_from_wrong_answers_and_not_revenue(study, monkeypatch):
    path, _, data = install(study, monkeypatch)
    _, settings = study
    w = data["windows"][0]
    w.update(pressure=_pressure(), calls=32, correct_input=43100, correct_output=1200)
    w["models"]["quote"].update(correct=1014, unsafe=1, failures=9)
    path.write_text(json.dumps(data))
    monkeypatch.setenv("FARADAY_STUDENT_CAPACITY_SHA256", digest(path))
    with TestClient(create_app(settings)) as http:
        http.headers["Authorization"] = "Bearer " + settings.token
        row = http.get(URL + "/capacity?classifiers=true").json()["windows"][0]
        assert row["pressure"] == _pressure()
        assert 1 <= row["margin_minutes"] <= 60
        assert row["failures"] == 9 and row["unsafe"] == 1
        assert row["correct"] == 1014 and row["requests"] == 1024 and not row["passes"]
        assert row["revenue_hour"] == pytest.approx(
            0.5 * (43100 * 0.1 + 1200 * 0.5) / 1e6 * 3600 / w["seconds"]
        )

    async def run():
        async with stdio(api, settings) as client:
            result = await tool(client, "compare_serving_capacity", classifiers=True)
            assert result["windows"] == [row]

    with operator(settings) as api:
        asyncio.run(run())


@pytest.mark.parametrize(
    "change",
    [
        {"training_vcpu": 0.6},
        {"rejected": 9},
        {"withdrawn": 1},
        {"withdrawn": -1},
        {"peak_pending": 257},
        {"max_pending": 0},
        {"peak_pending": 255},
        {"max_in_flight": 0},
        {"max_in_flight": True},
        {"max_in_flight": 1025},
        {"rejected": -1},
        {"training_vcpu": -1},
    ],
)
def test_reject_impossible_pressure(study, monkeypatch, change):
    _, _, data = install(study, monkeypatch)
    w = data["windows"][0]
    w["models"]["quote"].update(correct=1016, failures=8)
    w["pressure"] = _pressure()
    Report.model_validate(data)
    w["pressure"].update(change)
    with pytest.raises(ValueError):
        Report.model_validate(data)


def test_http_count_excludes_pre_dispatch_rejections(study, monkeypatch):
    _, _, data = install(study, monkeypatch)
    w = data["windows"][0]
    w["models"]["quote"].update(correct=512, failures=512)
    w.update(calls=16, pressure=_pressure(rejected=512), correct_input=20000, correct_output=512)
    Report.model_validate(data)
    for calls in [15, 513]:
        w["calls"] = calls
        with pytest.raises(ValueError):
            Report.model_validate(data)


@pytest.mark.parametrize(
    "change", [{"max_pending": 512}, {"max_in_flight": 2}, {"training_vcpu": 0}]
)
def test_pressure_matches_offered_load_not_outcome(study, monkeypatch, change):
    _, _, data = install(study, monkeypatch)
    data["teachers"]["other"] = data["teachers"]["test"]
    a = data["windows"][0]
    a["pressure"] = _pressure(rejected=0, peak_pending=5)
    b = {
        **a,
        "receipt": "c" * 64,
        "traffic": "other",
        "pressure": _pressure(rejected=0, peak_pending=11),
    }
    data["windows"].append(b)
    Report.model_validate(data)
    with pytest.raises(ValueError, match="Match target rates"):
        Report.model_validate(data | dict(windows=[a, b, a | dict(receipt="e" * 64)]))
    b["pressure"].update(change)
    with pytest.raises(ValueError, match="Match target rates"):
        Report.model_validate(data)


def test_waiting_rows_may_expire_before_dispatch(study, monkeypatch):
    _, _, data = install(study, monkeypatch)
    w = data["windows"][0]
    w["models"]["quote"].update(correct=32, failures=992)
    w.update(
        calls=1,
        pressure=_pressure(rejected=0, withdrawn=992),
        correct_input=1000,
        correct_output=32,
    )
    Report.model_validate(data)
    # Without the 992 withdrawn rows this would imply a POST with 1024 rows.
    del w["pressure"]["withdrawn"]
    with pytest.raises(ValueError):
        Report.model_validate(data)
