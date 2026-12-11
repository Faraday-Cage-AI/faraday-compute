"""Exercise the actual lightweight probe against HTTP, auth and storage failures."""

import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from faraday_compute.config import Settings
from faraday_compute.health_probe import check_ready


@pytest.fixture
def probe_target(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    token_file = tmp_path / "token"
    token_file.write_text("synthetic-probe-token-" * 3)
    target = SimpleNamespace(
        status=200,
        body=b'{"status":"ok","mode":"plan-only"}',
        headers={},
        requests=[],
        token=token_file.read_text(),
        data=data,
        token_file=token_file,
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            authorized = self.headers.get("Authorization") == f"Bearer {target.token}"
            target.requests.append((self.path, authorized))
            self.send_response(target.status if authorized else 401)
            for key, value in target.headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(target.body)

        def log_message(self, *_args):
            pass

        do_POST = do_GET

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    target.port = server.server_port
    target.environment = {
        "PYTHONPATH": str(Path("src").resolve()),
        "FARADAY_DATA_DIR": str(data),
        "FARADAY_API_TOKEN_FILE": str(token_file),
        "HTTP_PROXY": "http://127.0.0.1:1",
        "http_proxy": "http://127.0.0.1:1",
        "NO_PROXY": "",
    }
    try:
        yield target
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def probe(target):
    # -S removes site-packages. Importing the full CLI or other dependencies
    # must fail here, rather than quietly restoring the expensive startup path.
    return subprocess.run(
        [sys.executable, "-S", "-m", "faraday_compute.health_probe", "--port", str(target.port)],
        env=target.environment,
        capture_output=True,
        text=True,
        timeout=5,
    )


def test_probe_authenticates_without_third_party_imports_or_proxy_use(probe_target):
    result = probe(probe_target)
    assert result.returncode == 0 and result.stdout == "ready\n" and result.stderr == ""
    assert probe_target.requests == [("/healthz", True)]
    assert not list(probe_target.data.iterdir())


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (401, b"unauthorized"),
        (503, b"unavailable"),
        (200, b"not json"),
        (200, b'{"status":"not ready"}'),
        (200, b"[]"),
        (200, b"x" * 4097),
    ],
)
def test_probe_fails_closed_and_does_not_echo_response_content(probe_target, status, body):
    probe_target.status, probe_target.body = status, body
    result = probe(probe_target)
    assert result.returncode == 1 and result.stdout == "" and result.stderr == "not ready\n"
    assert probe_target.token not in result.stderr


def test_probe_refuses_redirects_and_never_forwards_credentials(probe_target):
    probe_target.status = 302
    probe_target.headers = {"Location": f"http://127.0.0.1:{probe_target.port}/redirect-target"}
    result = probe(probe_target)
    assert result.returncode == 1 and result.stderr == "not ready\n"
    assert probe_target.requests == [("/healthz", True)]


def test_probe_requires_current_credentials_and_completed_restore(probe_target):
    probe_target.token_file.write_text("wrong-token-" * 4)
    assert probe(probe_target).returncode == 1
    assert probe_target.requests[-1] == ("/healthz", False)
    probe_target.token_file.write_text(probe_target.token)
    marker = probe_target.data / ".restore-in-progress"
    marker.write_text("pending")
    result = probe(probe_target)
    assert result.returncode == 1 and result.stderr == "not ready\n"
    assert marker.read_text() == "pending"
    marker.unlink()
    assert probe(probe_target).returncode == 0
    probe_target.token_file.unlink()
    result = probe(probe_target)
    assert result.returncode == 1 and result.stderr == "not ready\n"


def test_probe_requires_a_durable_write(probe_target, monkeypatch):
    writes = []

    def disk_full(fd):
        writes.append(fd)
        raise OSError("synthetic storage cannot commit")

    monkeypatch.setattr(os, "fsync", disk_full)
    with pytest.raises(OSError, match="cannot commit"):
        check_ready(Settings(probe_target.data, token=probe_target.token), probe_target.port)
    assert len(writes) == 1 and not list(probe_target.data.iterdir())


def test_probe_exits_nonzero_for_missing_storage_and_unreachable_operator(probe_target):
    probe_target.environment["FARADAY_DATA_DIR"] = str(probe_target.data / "missing")
    result = probe(probe_target)
    assert result.returncode == 1 and result.stderr == "not ready\n"
    probe_target.environment["FARADAY_DATA_DIR"] = str(probe_target.data)
    # The loopback server has no listener on this explicitly reserved/released port.
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    probe_target.port = server.server_port
    server.server_close()
    result = probe(probe_target)
    assert result.returncode == 1 and result.stderr == "not ready\n"


def test_container_and_porter_use_the_standalone_probe():
    command = ["python", "-m", "faraday_compute.health_probe"]
    template = json.loads(Path("deploy/porter/helm-overrides.json").read_text())
    probes = template["faraday-compute-web"]["health"]["overrides"]["probes"]
    for name, args in [("readinessProbe", []), ("livenessProbe", ["--live"])]:
        assert probes[name]["exec"]["command"] == command + args
        assert probes[name]["timeoutSeconds"] == 5
    assert (
        f"CMD {json.dumps(command + ['--live'])}" in Path("deploy/operator.Dockerfile").read_text()
    )


def test_liveness_probe_uses_authenticated_loopback_and_checks_storage(probe_target):
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-m",
            "faraday_compute.health_probe",
            "--live",
            "--port",
            str(probe_target.port),
        ],
        env=probe_target.environment,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0
    assert probe_target.requests == [("/livez", True)]
    (probe_target.data / ".restore-in-progress").touch()
    from faraday_compute.health_probe import check_alive

    with pytest.raises(ValueError, match="restore"):
        check_alive(Settings(probe_target.data, token=probe_target.token), probe_target.port)


def test_existing_host_check_command_keeps_the_same_behavior(probe_target, monkeypatch):
    from typer.testing import CliRunner

    from faraday_compute.cli import app

    for key, value in probe_target.environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("FARADAY_API_TOKEN", raising=False)
    result = CliRunner().invoke(app, ["host", "check", "--port", str(probe_target.port)])
    assert result.exit_code == 0 and result.stdout.strip() == "ready"
    probe_target.status = 503
    result = CliRunner().invoke(app, ["host", "check", "--port", str(probe_target.port)])
    assert result.exit_code == 1


def drain_hook(target):
    return subprocess.run(
        [sys.executable, "-S", "-m", "faraday_compute.operator_drain", "--port", str(target.port)],
        env=target.environment,
        capture_output=True,
        text=True,
        timeout=9,
    )


def test_drain_hook_authenticates_without_dependencies_or_proxy_use(probe_target):
    probe_target.body = b'{"status":"draining"}'
    result = drain_hook(probe_target)
    assert result.returncode == 0 and result.stdout == "draining\n" and result.stderr == ""
    assert probe_target.requests == [("/v1/operator/drain", True)]


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (401, b"private error"),
        (503, b"unavailable"),
        (200, b"not json"),
        (200, b'{"status":"ok"}'),
        (200, b"x" * 4097),
        (302, b"redirect"),
    ],
)
def test_drain_hook_refuses_invalid_responses_without_echoing_or_redirecting(
    probe_target, status, body
):
    probe_target.status, probe_target.body = status, body
    probe_target.headers = {"Location": f"http://127.0.0.1:{probe_target.port}/redirect-target"}
    result = drain_hook(probe_target)
    assert result.returncode == 1 and result.stdout == "" and result.stderr == "drain failed\n"
    assert probe_target.token not in result.stderr
    assert probe_target.requests == [("/v1/operator/drain", True)]
