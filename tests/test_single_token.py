import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_distill import prepare
from test_inference_study import URL, receipt
from test_inference_study import study as study

from faraday_compute.api import create_app
from faraday_compute.efficiency import distill, runs
from faraday_compute.efficiency.study import calibration_data, load_study, summarize


@pytest.mark.parametrize(
    "invalid",
    [
        {"output": "SHIP"},
        {"output": "ship "},
        {"output": "ship\nexplanation"},
        {"output": "other"},
        {"output": "ship", "stop": True},
    ],
)
def test_token_mode_never_gives_partial_credit(invalid):
    raw = receipt()["result"]
    first, second = raw["answers"]
    first.update(output="ship", stop=False, tokens=1)
    second.update(stop=False, tokens=1)
    second.update(invalid)
    grade = summarize(raw, ["ship", "ship"], None, token_labels=["hold", "ship"])
    assert grade["correct"] == 1 and grade["truncated"] == 1
    assert summarize(raw, ["ship", "ship"], None)["truncated"] >= 1
    first["tokens"] = 2
    with pytest.raises(ValueError, match="exactly one"):
        summarize(raw, ["ship", "ship"], None, token_labels=["hold", "ship"])


def test_classification_contract_is_explicit_and_paired(study):
    folder, settings = study
    _, old = prepare(folder, settings.tenant)
    path = folder / "study.json"
    obj = json.loads(path.read_bytes())
    obj["numeric"]["single_token"] = True
    runs.save(path, obj)
    with pytest.raises(ValueError, match="requires max_tokens"):
        load_study(folder, settings.tenant)
    obj["max_tokens"] = 1
    runs.save(path, obj)
    cfg, stamp = load_study(folder, settings.tenant)
    assert stamp != old
    rows = distill.dataset(folder, cfg, calibration_data(folder, cfg))
    answers = [dict(output="ship" if i >= 8 else "hold", tokens=1, stop=False) for i in range(16)]
    assert distill.distill(cfg, rows, answers)["labels"] == ["hold", "ship"]
    with pytest.raises(ValueError, match="Unusable"):
        distill.distill(cfg, rows, answers[:-1] + [dict(output="Ship", tokens=1, stop=False)])
    with TestClient(create_app(settings)) as api:
        api.headers["Authorization"] = "Bearer " + settings.token
        assert api.get(URL).json()["single_token"] is True
        data = dict(
            id=str(uuid4()),
            study=stamp,
            model="test",
            repeats=1,
            approved=True,
            calibrate=False,
            variants=[dict(width=4, bits=16, mode="prefix")],
        )
        assert api.post(URL, json=data).status_code == 409
        assert not (folder / "runs" / data["id"]).exists()
