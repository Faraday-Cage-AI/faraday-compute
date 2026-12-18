"""A completed trial should not send new inputs to a different adapter without review."""

import json
from uuid import uuid4

import pytest
from test_local_evaluation import answer, completed, example
from test_local_label_names import PAIRS
from test_local_lora import WEIGHTS, authorized
from test_reviewed_lora import enabled as enabled
from test_reviewed_lora import finish, start, wait

from faraday_compute.local_lora import prediction
from faraday_compute.local_lora.runs import gpu_lease
from faraday_compute.source_data import encode, sha

EXTRA = [{"prompt": "Please collect the unopened box on Thursday", "label": "desk-c"}]


def train(api, url, state, *, names=None, extra=None):
    preview = api.post(url + "/preview", json={"label_names": names, "examples": extra}).json()
    assert state["review"] == preview["review"]
    review = state["review"]
    request = start(
        preview,
        label_names=names,
        examples=extra,
        compare_to=review["sha256"],
        replace_id=review["alternative_id"],
    )
    response = api.post(url, json=request)
    assert response.status_code == 202, response.text
    return request


def pair(api, workers):
    url, first, _ = completed(api, workers)
    train(api, url, first, extra=EXTRA)
    finish(workers[-1], index=2)
    latest = wait(api, url, "completed")
    review = latest["review"]
    assert review["active_id"] == first["result_id"]
    assert review["alternative_id"] == latest["result_id"] != first["result_id"]
    assert latest["earlier_names"] == PAIRS
    assert latest["result"]["previous"]["regressions"] > 0
    return url, latest


def choice(state):
    review = state["review"]
    metric = "regressions" if review["alternative_id"] == state["result_id"] else "fixed"
    return {
        "approved": True,
        "review_sha256": review["sha256"],
        "regressions": state["result"]["previous"][metric],
    }


def test_current_predictions_and_reversible_comparison_across_restart(enabled, monkeypatch):
    settings, workers = enabled
    with authorized(settings) as api:
        url, state = pair(api, workers)
        first, second = state["review"]["active_id"], state["result_id"]
        for run in (first, second):
            assert api.get(f"{url}/{run}/adapter").content == WEIGHTS
        body = choice(state)
        path = f"{url}/{second}/select"
        assert api.post(path, json=body, headers={"Authorization": ""}).status_code == 401
        for delta in ({"approved": False}, {"regressions": 0}, {"review_sha256": "a" * 64}):
            assert api.post(path, json={**body, **delta}).status_code == 409
        assert api.post(f"{url}/{first}/select", json=body).status_code == 409
        assert api.get(url).json() == state
        summary = api.get(url + "?summary_only=true").text
        assert (
            "desk-" not in summary
            and "Support" not in summary
            and EXTRA[0]["prompt"] not in summary
        )
        assert "pair" not in json.loads(summary)
        assert EXTRA[0]["prompt"] not in (workers[0].folder.parent / "history.json").read_text()

    def invoke(python, folder, lease, payload):
        return [answer(0, 0) for _ in payload.prompts]

    monkeypatch.setattr(prediction, "invoke", invoke)
    probe = {"approved": True, "prompt": "This is an unseen query", "adapter_sha256": sha(WEIGHTS)}
    with authorized(settings) as api:
        assert api.get(url).json() == state
        assert api.post(f"{url}/{second}/predict", json=probe).status_code == 409
        assert api.post(f"{url}/{first}/predict", json=probe).json()["tuned"]["label"] == "desk-b"
        for run in (first, second):
            assert api.post(f"{url}/{run}/evaluate", json=example()).status_code == 200
        assert (
            api.post(
                f"{url}/{second}/evaluate",
                json=example([{"prompt": EXTRA[0]["prompt"], "expected": "desk-c"}]),
            ).status_code
            == 409
        )
        assert (
            api.post(
                f"{url}/{first}/evaluate",
                json=example([{"prompt": EXTRA[0]["prompt"], "expected": "desk-c"}]),
            ).status_code
            == 409
        )
        with gpu_lease(workers[0].folder.parents[2]):
            assert api.post(path, json=body).status_code == 409
        switched = api.post(path, json=body).json()
        assert switched["review"]["active_id"] == second
        assert switched["review"]["alternative_id"] == first
        assert switched["result"] == state["result"]
        assert api.post(f"{url}/{first}/predict", json=probe).status_code == 409
        assert api.post(f"{url}/{second}/predict", json=probe).json()["tuned"]["label"] == "desk-a"
    with authorized(settings) as api:
        assert api.get(url).json() == switched
        restored = api.post(f"{url}/{first}/select", json=choice(switched)).json()
        assert restored["review"]["active_id"] == first
        assert api.post(path, json=body).status_code == 409
        assert len(workers) == 2


@pytest.mark.parametrize("promote", [True, False])
def test_third_run_only_replaces_acknowledged_inactive_model_on_success(enabled, promote):
    settings, workers = enabled
    with authorized(settings) as api:
        url, state = pair(api, workers)
        first, second = state["review"]["active_id"], state["result_id"]
        path = f"{url}/{second}/select"
        if promote:
            state = api.post(path, json=choice(state)).json()
        keep = second if promote else first
        discard = first if promote else second
        review = state["review"]
        assert review["alternative_id"] == discard
        raw = api.post(url + "/preview", json={"label_names": None}).json()
        for delta in (
            {},
            {"compare_to": review["sha256"]},
            {"compare_to": review["sha256"], "replace_id": keep},
            {"compare_to": "a" * 64, "replace_id": discard},
            {"compare_to": review["sha256"], "replace_id": discard, "run_id": first},
        ):
            assert api.post(url, json=start(raw, **delta)).status_code == 409
        for mode in ["stopped", "failed", "completed"]:
            new = train(api, url, state)
            assert api.post(f"{url}/{discard}/select", json=choice(state)).status_code == 409
            if mode == "stopped":
                assert api.post(f"{url}/{new['run_id']}/stop").status_code == 200
            else:
                finish(workers[-1], truncate=mode == "failed")
            current = wait(api, url, mode)
            if mode != "completed":
                assert current["review"] == review
                assert all(w.folder.exists() for w in workers[:2])
            state = current
        assert state["review"]["active_id"] == keep
        assert state["review"]["alternative_id"] == new["run_id"]
        assert state["result"]["previous"]["run_id"] == keep
        assert api.get(f"{url}/{discard}/adapter").status_code == 404
        assert not workers[0 if promote else 1].folder.exists()
        assert api.get(f"{url}/{keep}/adapter").content == WEIGHTS
        if promote:
            assert (
                api.post(
                    f"{url}/{keep}/evaluate",
                    json=example([{"prompt": EXTRA[0]["prompt"], "expected": "desk-c"}]),
                ).status_code
                == 409
            )
            assert "Support" not in (workers[-1].folder.parent / "history.json").read_text()


@pytest.mark.parametrize("part", ["earlier", "latest", "previous", "revision"])
def test_corrupt_pair_never_replaces_or_exports_a_model(enabled, part):
    settings, workers = enabled
    with authorized(settings) as api:
        url, both = pair(api, workers)
        if part in ("earlier", "latest"):
            p = workers[0 if part == "earlier" else 1].folder / "report.json"
            result = json.loads(p.read_text())
            result["tuned"][0]["index"] = None
        else:
            p = workers[0].folder.parent / "history.json"
            result = json.loads(p.read_text())
            if part == "previous":
                result["previous"]["choices"][0]["index"] = None
            else:
                result["pair"]["active_id"] = str(uuid4())
        p.write_bytes(encode(result))
        assert api.get(url).status_code == 503
        assert api.get(f"{url}/{both['result_id']}/adapter").status_code == 503
        assert api.post(f"{url}/{both['result_id']}/select", json=choice(both)).status_code == 503
        assert len(workers) == 2
