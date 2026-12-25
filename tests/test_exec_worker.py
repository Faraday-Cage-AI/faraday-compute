"""The Python side of the Go-to-Python execution contract (docs/execution-contract.md).

The Go adapter has its own tests against this worker (backend/internal/pyexec). These
check the worker alone: the event grammar, failure codes, and that a job run through the
contract gives the answer the in-process code gives.
"""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_cpu_trial import save
from test_source_api import client_for

from faraday_compute import cpu_trial, exec_worker
from faraday_compute.environment_data import EnvironmentStore

DIGEST = "ab" * 32


@pytest.fixture
def fixture(settings):
    with client_for(settings) as api:
        report = save(api)
    store = EnvironmentStore(settings.data_dir / settings.tenant / "sources")
    manifest = store.load("environments", report["environment_id"])
    return settings, store, report, manifest


def request_for(settings, report, manifest, **changes):
    request = {
        "v": 1,
        "kind": "cpu_trial",
        "job_id": "job-1",
        "generation": 1,
        "attempt": 1,
        "tenant": settings.tenant,
        "data_dir": str(settings.data_dir.resolve()),
        "artifacts": [
            {"kind": "environments", "id": manifest["id"], "files": manifest["files"]},
        ],
        "inputs": {
            "expected_dev_sha256": report["dev_sha256"],
            "mode": report["cpu_trial"],
            "approved": True,
        },
        "limits": {"deadline_seconds": 60},
    }
    request.update(changes)
    return request


def start(tmp_path, request, code=None):
    (tmp_path / "request.json").write_text(json.dumps(request))
    command = [sys.executable, "-m", "faraday_compute.exec_worker", "--workdir", str(tmp_path)]
    if code:
        command = [sys.executable, "-c", code, "--workdir", str(tmp_path)]
    env = {**os.environ, "PYTHONPATH": str(Path(exec_worker.__file__).parent.parent)}
    return subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env
    )


def events(process):
    out, err = process.communicate(timeout=120)
    lines = out.splitlines()
    return [json.loads(line) for line in lines], process.returncode, err


def outcome(tmp_path, request, code=None):
    found, status, err = events(start(tmp_path, request, code))
    assert found, err
    assert all(e["v"] == 1 for e in found)
    *progress, last = found
    assert all(e["type"] == "progress" for e in progress), found
    assert [e["seq"] for e in progress] == list(range(1, len(progress) + 1))
    return progress, last, status


def test_cpu_trial_matches_the_in_process_run(fixture, tmp_path):
    settings, store, report, manifest = fixture
    progress, last, status = outcome(tmp_path, request_for(settings, report, manifest))
    assert status == 0 and last["type"] == "result", last
    assert [p["stage"] for p in progress] == ["verify_artifacts", "fit_and_score", "finish"]
    assert [p["completed"] for p in progress] == sorted(p["completed"] for p in progress)

    from types import SimpleNamespace

    package = {k: manifest[k] for k in ("id", "dataset_id", "files", "counts", "metric")}
    package["evidence_kind"] = manifest["evidence_kind"]
    expected = cpu_trial.run(
        SimpleNamespace(artifacts=store),
        package,
        cpu_trial.TrialRequest(
            expected_dev_sha256=report["dev_sha256"], mode=report["cpu_trial"], approved=True
        ),
    )
    got = last["result"]
    timings = {"fit_ms", "baseline", "candidate"}
    assert {k: v for k, v in got.items() if k not in timings} == {
        k: v for k, v in expected.items() if k not in timings
    }
    for side in ("baseline", "candidate"):
        assert got[side]["correct"] == expected[side]["correct"]
    assert got["provider_requests"] == 0 and got["retained"] is False


def test_probe_returns_a_prediction(fixture, tmp_path):
    settings, _, report, manifest = fixture
    request = request_for(settings, report, manifest)
    request["inputs"]["probe"] = "Order 803 was cleared to ship. Reply hold or release."
    _, last, status = outcome(tmp_path, request)
    assert status == 0 and set(last["result"]["prediction"]) == {"baseline", "candidate"}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda r, m: r.update(v=2), "unsupported_contract"),
        (lambda r, m: r.update(v="1"), "unsupported_contract"),
        (lambda r, m: r.update(kind="shell"), "unsupported_kind"),
        (lambda r, m: r.update(job_id=""), "invalid_request"),
        (lambda r, m: r.update(generation=0), "invalid_request"),
        (lambda r, m: r.update(data_dir="relative"), "invalid_request"),
        (lambda r, m: r.update(tenant="../x"), "invalid_request"),
        (lambda r, m: r.update(artifacts=[]), "invalid_request"),
        (lambda r, m: r.update(inputs=[]), "invalid_request"),
        (
            lambda r, m: r["artifacts"][0].update(id="../../etc"),
            "invalid_request",
        ),
        (lambda r, m: r["artifacts"][0].update(id=DIGEST), "artifact_missing"),
        (
            lambda r, m: r["artifacts"][0]["files"].update({"dev.tasks.jsonl": DIGEST}),
            "artifact_mismatch",
        ),
        (lambda r, m: r["artifacts"][0]["files"].pop("dev.tasks.jsonl"), "artifact_mismatch"),
        (lambda r, m: r["inputs"].update(expected_dev_sha256=DIGEST), "input_rejected"),
        (lambda r, m: r["inputs"].update(approved=False), "invalid_request"),
        (lambda r, m: r["inputs"].update(provider="x"), "invalid_request"),
        (lambda r, m: r["inputs"].update(probe="x", include_examples=True), "invalid_request"),
    ],
)
def test_failures_carry_a_contract_code(fixture, tmp_path, change, code):
    settings, _, report, manifest = fixture
    request = request_for(settings, report, manifest)
    change(request, manifest)
    progress, last, status = outcome(tmp_path, request)
    assert (last["type"], last["code"], status) == ("failure", code, 1), last
    assert last["message"] and len(last["message"]) <= 500


def withdraw(settings, store, report, manifest):
    from faraday_compute.source_eligibility import SourceEligibility

    snapshot = store.metadata("datasets", manifest["dataset_id"])["spec"]["snapshot_ids"][0]
    status = SourceEligibility(settings).withdraw_upload(manifest["dataset_id"], snapshot, "tester")
    assert status["state"] == "blocked"


def test_a_withdrawn_upload_is_refused_before_any_training(fixture, tmp_path):
    settings, store, report, manifest = fixture
    request = request_for(settings, report, manifest)
    _, last, status = outcome(tmp_path, request)
    assert last["type"] == "result"
    withdraw(settings, store, report, manifest)
    progress, last, status = outcome(tmp_path, request)
    assert (last["type"], last["code"], status) == ("failure", "input_rejected", 1), last
    assert "withdrawn" in last["message"]
    assert [p["stage"] for p in progress] == ["verify_artifacts"]  # nothing ran


def test_an_approval_withdrawn_during_the_run_leaves_no_result(fixture, tmp_path):
    settings, store, report, manifest = fixture
    snapshot = store.metadata("datasets", manifest["dataset_id"])["spec"]["snapshot_ids"][0]
    code = (
        "import sys, faraday_compute.exec_worker as w\n"
        "from faraday_compute.config import Settings\n"
        "from faraday_compute.source_eligibility import SourceEligibility\n"
        "real = w.HANDLERS['cpu_trial']\n"
        "def run_then_withdraw(request, *a):\n"
        "    result = real(request, *a)\n"
        "    settings = Settings(data_dir=__import__('pathlib').Path(request['data_dir']),\n"
        "                        tenant=request['tenant'])\n"
        f"    dataset, snapshot = '{manifest['dataset_id']}', '{snapshot}'\n"
        "    SourceEligibility(settings).withdraw_upload(dataset, snapshot, 'x')\n"
        "    return result\n"
        "w.HANDLERS['cpu_trial'] = run_then_withdraw\n"
        "sys.exit(w.main(sys.argv[1:]))\n"
    )
    progress, last, status = outcome(tmp_path, request_for(settings, report, manifest), code)
    assert (last["type"], last["code"], status) == ("failure", "input_rejected", 1), last
    assert not any(e["type"] == "result" for e in progress + [last])


@pytest.mark.parametrize(
    "patch",
    [
        # Opening the store connects to the database and checks the schema.
        "SourceEligibility.__init__ = down",
        # A failure inside the approval query itself.
        "SourceEligibility.inspect = lambda *a, **k: {'state': 'unavailable', 'usable': False,"
        " 'reason': 'Source approval cannot be checked. Retry when storage is available.'}",
    ],
)
def test_a_database_outage_is_retryable_not_internal(fixture, tmp_path, patch):
    settings, _, report, manifest = fixture
    code = (
        "import sys, psycopg, faraday_compute.exec_worker as w\n"
        "from faraday_compute.source_eligibility import SourceEligibility\n"
        "def down(*a, **k):\n"
        "    raise psycopg.OperationalError('connection refused')\n"
        f"{patch}\n"
        "sys.exit(w.main(sys.argv[1:]))\n"
    )
    _, last, status = outcome(tmp_path, request_for(settings, report, manifest), code)
    assert (last["type"], last["code"], status) == ("failure", "runtime_unavailable", 1), last


def test_a_missing_or_unreadable_request_is_invalid(tmp_path):
    process = subprocess.Popen(
        [sys.executable, "-m", "faraday_compute.exec_worker", "--workdir", str(tmp_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(exec_worker.__file__).parent.parent)},
    )
    found, status, _ = events(process)
    assert [(e["type"], e["code"]) for e in found] == [("failure", "invalid_request")]
    assert status == 1


def test_library_output_cannot_corrupt_the_event_stream(fixture, tmp_path):
    settings, _, report, manifest = fixture
    request = request_for(settings, report, manifest)
    code = (
        "import sys, faraday_compute.exec_worker as w\n"
        "real = w.HANDLERS['cpu_trial']\n"
        "def noisy(*a):\n"
        "    print('a library wrote to stdout')\n"
        "    sys.stdout.write('and without a newline')\n"
        "    return real(*a)\n"
        "w.HANDLERS['cpu_trial'] = noisy\n"
        "sys.exit(w.main(sys.argv[1:]))\n"
    )
    _, last, status = outcome(tmp_path, request, code)
    assert status == 0 and last["type"] == "result"


def test_an_unexpected_error_is_internal_and_leaks_nothing(fixture, tmp_path):
    settings, _, report, manifest = fixture
    code = (
        "import sys, faraday_compute.exec_worker as w\n"
        "def boom(*a):\n"
        "    raise RuntimeError('customer row 4411 failed')\n"
        "w.HANDLERS['cpu_trial'] = boom\n"
        "sys.exit(w.main(sys.argv[1:]))\n"
    )
    process = start(tmp_path, request_for(settings, report, manifest), code)
    found, status, err = events(process)
    assert (found[-1]["type"], found[-1]["code"], status) == ("failure", "internal", 1)
    assert "4411" not in json.dumps(found) and "4411" in err


def test_sigterm_reports_canceled_and_exits(fixture, tmp_path):
    settings, _, report, manifest = fixture
    code = (
        "import sys, time, faraday_compute.exec_worker as w\n"
        "w.HANDLERS['cpu_trial'] = lambda *a: time.sleep(120)\n"
        "sys.exit(w.main(sys.argv[1:]))\n"
    )
    process = start(tmp_path, request_for(settings, report, manifest), code)
    first = json.loads(process.stdout.readline())
    assert first["type"] == "progress"
    time.sleep(0.5)
    started = time.monotonic()
    process.send_signal(signal.SIGTERM)
    rest, err = process.communicate(timeout=10)
    last = json.loads(rest.splitlines()[-1])
    assert (last["type"], last["code"], process.returncode) == ("failure", "canceled", 1), err
    assert time.monotonic() - started < 5
