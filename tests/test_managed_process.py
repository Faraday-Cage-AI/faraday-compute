"""Exercise the local worker lock without starting training or serving."""

import fcntl
import json
import time

import pytest

from faraday_compute import managed_process


@pytest.fixture(autouse=True)
def no_worker(monkeypatch):
    # The supervisor normally owns the entire child process.
    monkeypatch.setattr(managed_process.signal, "signal", lambda *_: None)
    monkeypatch.setattr(
        managed_process.subprocess, "Popen", lambda *a, **k: pytest.fail("launched")
    )


@pytest.mark.parametrize("role", ["training", "candidate"])
def test_stop_before_start_while_observer_holds_lock(tmp_path, monkeypatch, role):
    # The supervisor must persist a pending stop even if a status poll holds
    # the lock at the exact moment of launch.
    (tmp_path / f"{role}.stop").touch()
    with (tmp_path / f"{role}.lock").open("w") as observer:
        fcntl.flock(observer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        monkeypatch.setattr(managed_process.time, "sleep", lambda _: observer.close())
        managed_process.supervise(tmp_path, role, int(time.time()) + 30, [])
    result = json.loads((tmp_path / f"{role}.status.json").read_text())
    assert result["reason"] == "stopped"
    assert result["return_code"] is None


def test_another_supervisor_claims_during_the_wait(tmp_path, monkeypatch):
    marker = tmp_path / "training.started"
    with (tmp_path / "training.lock").open("w") as worker:
        fcntl.flock(worker, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def finish(_):
            marker.write_text("existing")
            worker.close()

        monkeypatch.setattr(managed_process.time, "sleep", finish)
        with pytest.raises(FileExistsError):
            managed_process.supervise(tmp_path, "training", int(time.time()) + 30, [])
    assert marker.read_text() == "existing"
    assert not (tmp_path / "training.status.json").exists()


@pytest.mark.parametrize("state", ["claimed", "stalled"])
def test_never_take_over_a_claimed_or_stalled_start(tmp_path, monkeypatch, state):
    marker = tmp_path / "training.started"
    if state == "claimed":
        marker.write_text("existing")
    sleeps = []
    monkeypatch.setattr(managed_process.time, "sleep", sleeps.append)
    with (tmp_path / "training.lock").open("w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            managed_process.supervise(tmp_path, "training", int(time.time()) + 30, [])
    if state == "claimed":
        assert not sleeps
        assert marker.read_text() == "existing"
    else:
        assert 0 < sum(sleeps) <= 0.5
        assert not marker.exists()
    assert not (tmp_path / "training.status.json").exists()
