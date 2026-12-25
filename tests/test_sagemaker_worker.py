"""AWS wire compatibility, privacy, lease and artifact admission boundaries."""

import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from faraday_compute.sagemaker_worker import application, load_runtime
from faraday_compute.trained_serving import ServingLimits


class Runtime:
    def __init__(self):
        self.expired = False
        self.calls = 0
        self.failure = False

    def _available(self):
        if self.expired:
            raise HTTPException(503, "Candidate serving lease expired")

    def complete(self, body):
        self._available()
        self.calls += 1
        if self.failure:
            raise ValueError(body.messages[0].content)
        if self.calls > 1:
            raise HTTPException(429, "Candidate request limit reached")
        return {"model": body.model, "choices": [{"message": {"content": "OK"}}]}


def test_sagemaker_contract_keeps_limits_and_redacts_request_errors():
    runtime = Runtime()
    with TestClient(application(runtime)) as client:
        ping = client.get("/ping")
        assert ping.status_code == 200 and ping.headers["cache-control"] == "no-store"
        body = {"model": "candidate", "messages": [{"role": "user", "content": "private"}]}
        assert client.post("/invocations", json={**body, "temperature": 1}).status_code == 422
        invalid = client.post("/invocations", json={**body, "stream": True})
        assert invalid.status_code == 422 and "private" not in invalid.text
        assert runtime.calls == 0
        assert client.post("/invocations", json=body).status_code == 200
        assert client.post("/invocations", json=body).status_code == 429
        runtime.failure = True
        failed = client.post("/invocations", json=body)
        assert failed.status_code == 503 and "private" not in failed.text
        runtime.expired = True
        assert client.get("/ping").status_code == 503
        assert client.post("/invocations", json=body).status_code == 503
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404


def test_oversize_batch_is_rejected_before_worker_dispatch():
    runtime = Runtime()
    with TestClient(application(runtime)) as client:
        response = client.post("/invocations", json={"cases": ["x" * 2_097_152]})
        assert response.status_code == 413
        assert runtime.calls == 0
        assert len(response.content) < 150


def test_worker_does_not_infer_reuse_permission_from_the_number_of_cases():
    permissions = []

    def evaluate(requests, *, reuse_prefix):
        permissions.append(reuse_prefix)
        return [{"model": req.model} for req in requests]

    body = {"model": "candidate", "messages": [{"role": "user", "content": "test"}]}
    cases = [{"id": f"{i:032x}", "request": body} for i in range(4)]
    with TestClient(application(SimpleNamespace(evaluate_batch=evaluate))) as client:
        for extra in ({}, {"reuse_prefix": False}, {"reuse_prefix": True}):
            assert client.post("/invocations", json={"cases": cases, **extra}).status_code == 200
        invalid = client.post("/invocations", json={"cases": cases, "reuse_prefix": "true"})
        assert invalid.status_code == 422
    assert permissions == [False, False, True]


def test_worker_rejects_credentials_without_importing_or_echoing_them():
    marker = "synthetic-private-key"
    result = subprocess.run(
        [sys.executable, "-m", "faraday_compute.sagemaker_worker", "serve"],
        env={**os.environ, "AWS_ACCESS_KEY_ID": marker},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0 and "credential material" in result.stderr
    assert marker not in result.stdout + result.stderr
    assert "load_runtime" not in result.stderr


def setup_limits(monkeypatch, **changes):
    data = ServingLimits(
        model="candidate", expires_at=int(time.time()) + 600, generation_timeout_seconds=25
    ).model_dump()
    data.update(changes)
    monkeypatch.setenv("FARADAY_SERVING_LIMITS", json.dumps(data))
    monkeypatch.setenv("FARADAY_ARTIFACT_SHA256", "a" * 64)


def test_unreviewed_expired_and_mismatched_artifacts_never_load_weights(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_ARTIFACT_SHA256", "")
    with pytest.raises(ValueError, match="reviewed artifact"):
        load_runtime(tmp_path)
    setup_limits(monkeypatch, expires_at=int(time.time()) - 1)
    with pytest.raises(ValueError, match="unexpired serving lease"):
        load_runtime(tmp_path)
    setup_limits(monkeypatch, expires_at=int(time.time()) + 86402)
    with pytest.raises(ValueError, match="one day"):
        load_runtime(tmp_path)
    setup_limits(monkeypatch, generation_timeout_seconds=30)
    with pytest.raises(ValueError, match="25 seconds"):
        load_runtime(tmp_path)
    setup_limits(monkeypatch)
    with monkeypatch.context() as patch:
        patch.setenv("FARADAY_EVALUATION_BASE_SHA256", "b" * 64)
        with pytest.raises(ValueError, match="base model"):
            load_runtime(tmp_path)
    (tmp_path / "run").mkdir()
    (tmp_path / "run/training-artifact.json").write_text(json.dumps({"sha256": "b" * 64}))
    with pytest.raises(ValueError, match="reviewed artifact"):
        load_runtime(tmp_path)


def test_gpu_required_before_model_loading(tmp_path, monkeypatch):
    setup_limits(monkeypatch)
    binding = dict(
        run_id="a" * 32,
        tenant="test",
        method="sft",
        max_steps=2,
        contract_sha256="b" * 64,
        dataset_sha256="c" * 64,
        base_model_sha256="d" * 64,
    )
    (tmp_path / "run").mkdir()
    (tmp_path / "run/training-artifact.json").write_text(
        json.dumps({"sha256": "a" * 64, "binding": binding})
    )
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(
            cuda=SimpleNamespace(
                is_available=lambda: False,
                device_count=lambda: 0,
            )
        ),
    )
    with pytest.raises(RuntimeError, match="exactly one CUDA GPU"):
        load_runtime(tmp_path)


@pytest.mark.skipif(
    platform.system() != "Linux" or platform.machine() != "x86_64",
    reason="The worker socket restriction requires native Linux x86_64",
)
def test_actual_sagemaker_http_server_under_kernel_restriction():
    # A real listening positive control exists before the child installs the
    # restriction. EPERM proves a kernel denial rather than a network outage.
    with socket.socket() as control, socket.socket() as candidate:
        control.bind(("127.0.0.1", 0))
        control.listen(1)
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
        candidate.close()
        source = f"""
import errno, socket
from faraday_compute.worker_egress import lock_egress
proof = lock_egress()
assert proof['uid'] > 0 and proof['effective_capabilities'] == 0
try:
    socket.create_connection({control.getsockname()!r}, timeout=1)
except OSError as error:
    assert error.errno == errno.EPERM
else:
    raise AssertionError('Outbound connection escaped the worker restriction')
from faraday_compute.sagemaker_worker import application
import uvicorn
class Runtime:
    def _available(self): pass
    def complete(self, body): return {{'model': body.model, 'checked': True}}
uvicorn.run(application(Runtime()), host='127.0.0.1', port={port},
            access_log=False, log_level='error')
"""
        child = subprocess.Popen(
            [sys.executable, "-c", source],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            ready = False
            for _ in range(100):
                if child.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/ping", timeout=1) as r:
                        ready = r.status == 200
                    break
                except OSError:
                    time.sleep(0.05)
            assert ready, "Restricted worker failed to start its real ASGI server"
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/invocations",
                data=json.dumps(
                    {"model": "candidate", "messages": [{"role": "user", "content": "synthetic"}]}
                ).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=3) as response:
                assert json.load(response) == {"model": "candidate", "checked": True}
        finally:
            child.terminate()
            try:
                child.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate(timeout=5)


@pytest.mark.parametrize("count", [2, 4])
def test_sharded_base_worker_honors_exact_device_count(tmp_path, monkeypatch, count):
    from faraday_compute.trained_serving import TrainedModel

    setup_limits(monkeypatch, gpu_count=count)
    monkeypatch.setenv("FARADAY_EVALUATION_BASE_SHA256", "a" * 64)
    cuda = SimpleNamespace(is_available=lambda: True, device_count=lambda: 1)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    with pytest.raises(RuntimeError, match="signed placement"):
        load_runtime(tmp_path)
    cuda.device_count = lambda: count

    def load(path, digest, limits):
        assert path == tmp_path and digest == "a" * 64 and limits.gpu_count == count
        return SimpleNamespace(model=SimpleNamespace(device=SimpleNamespace(type="cuda")))

    monkeypatch.setattr(TrainedModel, "from_base", staticmethod(load))
    assert load_runtime(tmp_path).runtime_load_ms >= 0


def test_minimal_inference_image_reaches_artifact_check_without_database(tmp_path):
    """Both artifact paths must work on the isolated worker without operator extras."""
    code = """
import os, sys, time, json
from pathlib import Path
class NoDatabase:
    def find_spec(self, name, *args):
        if name in ('psycopg', 'psycopg_pool', 'faraday_compute.store'):
            raise ModuleNotFoundError(name)
sys.meta_path.insert(0, NoDatabase())
from faraday_compute.sagemaker_worker import load_runtime, application
from faraday_compute.trained_serving import ServingLimits
application(None)
os.environ['FARADAY_ARTIFACT_SHA256'] = 'a'*64
os.environ['FARADAY_SERVING_LIMITS'] = ServingLimits(
    model='qwen3-next-80b', gpu_count=4, expires_at=int(time.time())+120,
    max_requests=8, max_input_tokens=720, max_output_tokens=48, generation_timeout_seconds=20,
).model_dump_json()
root=Path(sys.argv[1]).resolve()
(root/'run').mkdir()
(root/'run/training-artifact.json').write_text(json.dumps({'sha256': 'b'*64}))
for kind in ('archive', 'base model'):
    if kind == 'archive':
        os.environ.pop('FARADAY_EVALUATION_BASE_SHA256', None)
    else:
        os.environ['FARADAY_EVALUATION_BASE_SHA256'] = 'b'*64
    try:
        load_runtime(root)
    except ValueError as exc:
        assert kind in str(exc) and 'does not match' in str(exc), exc
    else:
        raise AssertionError('accepted mismatched digest')
"""
    subprocess.run([sys.executable, "-c", code, str(tmp_path)], check=True, timeout=45)
