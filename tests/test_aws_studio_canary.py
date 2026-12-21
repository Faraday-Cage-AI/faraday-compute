import importlib.util
import io
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "canary_check", Path(__file__).resolve().parents[1] / "deploy/aws/studio/canary_check.py"
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def catalog():
    return dict(
        available=True,
        synthetic_only=True,
        customer_uploads=False,
        execution="aws-sagemaker",
        compute=dict(device="gpu", profile_sha256="reviewed"),
        compute_allowance=dict(active_runs=0, max_active_runs=1, held_usd="0.00"),
        inference_allowance=dict(enabled=True, remaining_requests=2),
        compute_holds=[],
    )


@pytest.fixture
def replies(monkeypatch):
    state = {"catalog": catalog, "invalid_status": 401, "busy": False, "calls": []}

    class Local:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("127.0.0.1", 8080, 6)

        def request(self, method, path, headers):
            assert method == "GET"
            assert path in {probe.CATALOG, probe.REQUESTS, probe.WORKER, "/v1/session"}
            self.path = path
            self.auth = headers.get("Authorization")
            state["calls"].append((path, self.auth))

        def getresponse(self):
            body = {}
            code = state["invalid_status"]
            if self.auth == "Bearer accepted":
                code = 200
                if self.path == probe.CATALOG:
                    body = state["catalog"]()
                else:
                    assert self.path == probe.WORKER
                    running = not state.get("read_only", False)
                    body = dict(running=running, accepting=running, active=state["busy"], queued=0)
            response = io.BytesIO(json.dumps(body).encode())
            response.status = code
            response.getheader = lambda name: state.get("marker")
            return response

        def close(self):
            pass

    monkeypatch.setattr(probe.http.client, "HTTPConnection", Local)
    monkeypatch.setattr(probe.time, "sleep", lambda _: None)
    monkeypatch.setattr(probe, "CYCLES", 1)
    return state


def test_reads_are_bounded_and_results_contain_no_metadata(replies):
    proof = probe.exercise("accepted", "reviewed")
    assert proof["authorized"] == 12 and proof["rejected"] == 24
    assert len(replies["calls"]) == 38  # Two unmeasured ledger snapshots.
    assert sum(t is None for _, t in replies["calls"]) == 12
    assert proof["gpu_workload_tested"] is False
    assert "accepted" not in json.dumps(proof)
    assert "reviewed" not in json.dumps(proof)


@pytest.mark.parametrize("status", [200, 302, 500])
def test_only_unauthorized_is_a_valid_denial(replies, status):
    replies["invalid_status"] = status
    with pytest.raises(probe.Rejected, match="authorization"):
        probe.exercise("accepted", "reviewed")


@pytest.mark.parametrize(
    "field,value",
    [
        ("available", False),
        ("customer_uploads", True),
        ("synthetic_only", False),
        ("execution", "local-qualification"),
        ("compute", {"device": "gpu", "profile_sha256": "other"}),
        ("compute_allowance", {"active_runs": 1, "max_active_runs": 1}),
        ("inference_allowance", {"enabled": False}),
    ],
)
def test_rejects_wrong_or_busy_target_before_traffic(replies, field, value):
    replies["catalog"] = lambda: catalog() | {field: value}
    with pytest.raises(probe.Rejected):
        probe.exercise("accepted", "reviewed")
    assert len(replies["calls"]) == 1


def test_rejects_changed_reservations(replies):
    def changed():
        row = catalog()
        if len(replies["calls"]) > 1:
            row["compute_holds"].append({"reserved": "0.01"})
        return row

    replies["catalog"] = changed
    with pytest.raises(probe.Rejected, match="budget drift"):
        probe.exercise("accepted", "reviewed")


def test_rejects_busy_worker(replies):
    replies["busy"] = True
    with pytest.raises(probe.Rejected, match="worker readiness"):
        probe.exercise("accepted", "reviewed")


def test_errors_do_not_print_credentials_or_driver_text(monkeypatch, capsys):
    def error():
        raise ValueError("private configuration")

    monkeypatch.setattr(probe, "configuration", error)
    with pytest.raises(SystemExit) as result:
        probe.main()
    assert "private configuration" not in str(result.value)
    assert capsys.readouterr() == ("", "")


def test_read_only_startup_requires_marker_and_stopped_workers(replies):
    replies.update(read_only=True, catalog=lambda: catalog() | {"available": False})
    with pytest.raises(probe.Rejected, match="canary mode"):
        probe.exercise("accepted", "reviewed", read_only=True)
    replies.update(marker="read-only")
    assert probe.exercise("accepted", "reviewed", read_only=True)["read_only"]
    replies["read_only"] = False
    with pytest.raises(probe.Rejected, match="worker readiness"):
        probe.exercise("accepted", "reviewed", read_only=True)
