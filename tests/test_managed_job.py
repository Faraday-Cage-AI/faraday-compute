"""A fresh cloud node must not load data while policy attachment is incomplete."""

import socket
import sys

import pytest

from faraday_compute import managed_job


@pytest.mark.parametrize("role", ["training", "candidate"])
@pytest.mark.parametrize("open_host", ["1.1.1.1", "8.8.8.8", "169.254.169.254", "169.254.170.23"])
def test_reachable_destination_stops_before_claim_or_worker(tmp_path, monkeypatch, role, open_host):
    closed = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            closed.append(True)

    def connect(target, *, timeout):
        assert timeout == 3
        if target[0] == open_host:
            return Connection()
        raise TimeoutError()

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(sys, "argv", ["worker", "--role", role, "--claims", str(tmp_path)])
    monkeypatch.setattr(managed_job, "plain_path", lambda _: pytest.fail("Read claims too early"))
    monkeypatch.setattr(managed_job.os, "execv", lambda *_: pytest.fail("Started model work"))
    with pytest.raises(RuntimeError, match="no model work started"):
        managed_job.main()
    assert closed == [True] and not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "role,module", [("training", "training"), ("candidate", "trained_serving")]
)
def test_blocked_probes_preserve_exclusive_claim_and_worker_arguments(
    tmp_path, monkeypatch, role, module
):
    def blocked(*args, **kwargs):
        raise TimeoutError()

    launched = []
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "worker",
            "--role",
            role,
            "--claims",
            str(tmp_path),
            "--",
            "--config",
            "/control/job.json",
        ],
    )
    monkeypatch.setattr(managed_job.os, "execv", lambda *args: launched.append(args))
    managed_job.main()
    assert (tmp_path / f"{role}.started").read_text() == "started\n"
    assert launched == [
        (
            sys.executable,
            [sys.executable, "-m", f"faraday_compute.{module}", "--config", "/control/job.json"],
        )
    ]
    with pytest.raises(FileExistsError):
        managed_job.main()
    assert len(launched) == 1
