"""Real host shutdown with a loopback-only provider; run in a network-off image.

Requires a disposable named volume at /data. No real model or cloud credential.
"""

from __future__ import annotations

import http.client
import json
import os
import secrets
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import faraday_compute
from faraday_compute.config import Settings
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import InferenceEndpoint


def main():
    token = secrets.token_urlsafe(32)
    os.environ["FARADAY_API_TOKEN"] = token
    os.environ["SHUTDOWN_FIXTURE_KEY"] = "synthetic-local-provider-only"
    os.environ["FARADAY_TENANT"] = "shutdown-fixture"
    entered, release = threading.Event(), threading.Event()
    calls = []

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            entered.set()
            assert release.wait(75), "Fixture response was not released"
            body = json.dumps(
                {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "READY"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 1},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # The explicit SIGKILL case has no receiver.

        def log_message(self, *_args):
            pass

    provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = threading.Thread(target=provider.serve_forever, daemon=True)
    thread.start()
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    service = InferenceService(Settings.from_env())
    service.budgets.create(
        InferenceBudget(
            name="shutdown-proof",
            project="synthetic",
            max_usd="1",
            reserve_per_request_usd="0.10",
            approval_ref="Local network-off qualification only",
        )
    )
    service.register(
        InferenceEndpoint.model_validate(
            {
                "name": "shutdown-model",
                "provider": "custom",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "synthetic",
                "model_revision": "fixture-v1",
                "api_key_env": "SHUTDOWN_FIXTURE_KEY",
                "data_policy_ref": "Synthetic loopback only",
                "budget": "shutdown-proof",
                "limits": {"max_requests": 3, "timeout_seconds": 90, "max_output_tokens": 8},
                "pricing": {
                    "input_usd_per_million": 1,
                    "output_usd_per_million": 2,
                    "reviewed_on": "2026-12-11",
                    "source": "Synthetic rates",
                },
            }
        )
    )
    service.close()
    origin = f"http://127.0.0.1:{port}"

    def request(path, data=None, expected=200):
        req = urllib.request.Request(
            origin + path,
            data=None if data is None else json.dumps(data).encode(),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=85) as response:
                status, body = response.status, response.read()
        except urllib.error.HTTPError as exc:
            status, body = exc.code, exc.read()
        assert status == expected, (path, status)
        return json.loads(body)

    payload = {
        "model": "shutdown-model",
        "messages": [{"role": "user", "content": "Synthetic check"}],
    }
    process = None
    with tempfile.TemporaryFile() as log, ThreadPoolExecutor(max_workers=1) as executor:

        def start():
            child = subprocess.Popen(
                ["faraday", "host", "run", "--host", "127.0.0.1", "--port", str(port)],
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                for _ in range(100):
                    assert child.poll() is None, "Operator exited before readiness"
                    try:
                        if request("/healthz")["status"] == "ok":
                            return child
                    except (OSError, AssertionError):
                        time.sleep(0.1)
                raise AssertionError("Operator readiness timed out")
            except BaseException:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
                raise

        try:
            process = start()
            answer = executor.submit(request, "/v1/chat/completions", payload)
            assert entered.wait(5)
            hook = subprocess.run(
                ["python", "-S", "-m", "faraday_compute.operator_drain", "--port", str(port)],
                env={
                    **os.environ,
                    "PYTHONPATH": str(Path(faraday_compute.__file__).parent.parent),
                },
                capture_output=True,
                text=True,
                timeout=9,
            )
            assert hook.returncode == 0 and hook.stdout.strip() == "draining"
            assert request("/healthz", expected=503)["status"] == "draining"
            assert request("/livez")["status"] == "ok"
            request("/v1/chat/completions", payload, expected=503)
            assert len(request("/v1/inference/requests")) == 1 and len(calls) == 1
            process.send_signal(signal.SIGTERM)
            # A default 30-second pod grace would kill this legitimate answer.
            try:
                process.wait(timeout=31)
                raise AssertionError("Operator exited with a model request still in flight")
            except subprocess.TimeoutExpired:
                pass
            release.set()
            result = answer.result(timeout=10)
            assert result["choices"][0]["message"]["content"] == "READY"
            assert process.wait(timeout=10) in (0, -signal.SIGTERM)
            process = start()
            records = request("/v1/inference/requests")
            assert len(records) == 1 and records[0]["status"] == "completed"
            assert request("/v1/inference/budgets/shutdown-proof")["held_usd"] == "0.100000"
            assert len(calls) == 1

            # Forced termination is an unknown outcome, never permission to retry.
            entered.clear()
            release.clear()
            interrupted = executor.submit(request, "/v1/chat/completions", payload)
            assert entered.wait(5)
            process.kill()
            process.wait(timeout=5)
            release.set()
            try:
                interrupted.result(timeout=5)
                raise AssertionError("Killed operator unexpectedly returned an answer")
            except (OSError, http.client.HTTPException):
                pass
            process = start()
            records = request("/v1/inference/requests")
            assert sorted(r["status"] for r in records) == ["completed", "pending"]
            budget = request("/v1/inference/budgets/shutdown-proof")
            assert budget["held_usd"] == "0.200000" and len(calls) == 2
            print(
                json.dumps(
                    {
                        "status": "passed",
                        "long_request_survived_sigterm_seconds": 31,
                        "completion_and_hold_retained": True,
                        "forced_stop_kept_unknown_hold": True,
                        "automatic_retries": 0,
                        "paid_requests": 0,
                        "network": "loopback only",
                    }
                )
            )
        finally:
            release.set()
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            provider.shutdown()
            provider.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    main()
